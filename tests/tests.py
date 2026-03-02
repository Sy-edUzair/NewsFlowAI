"""
Tests for NewsScraper, RedditScraper, and all utils helpers.

Run with:
    pytest tests.py -v
    pytest tests.py -v -k "url"            # only URL-builder tests
    pytest tests.py -v -k "integration"    # only live integration tests (needs API keys)
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from utils import (
    CONTENT_CHAR_LIMIT,
    DAYS_BACK,
    GOOGLE_NEWS_BASE,
    MAX_ARTICLES_PER_TOPIC,
    MAX_POSTS_PER_TOPIC,
    REDDIT_DAYS_BACK,
    REDDIT_SEARCH_BASE,
    NewsAPIError,
    NewsScraperError,
    build_google_news_url,
    build_news_urls,
    build_reddit_search_url,
    build_reddit_search_urls,
    extract_articles_from_content,
    extract_reddit_posts_from_content,
    scrape_url_with_firecrawl,
    summarize_articles_to_script,
    summarize_reddit_posts,
)
from news_scraper import NewsScraper
from reddit_scraper import RedditScraper


SAMPLE_NEWS_CONTENT = """
1. AI Regulation Bill Passes Senate
Source: Reuters
The Senate passed landmark AI legislation that requires transparency from major model providers.

2. Tech Giants Form AI Safety Consortium
Source: Bloomberg
Apple, Google, and Microsoft jointly announced a new body to oversee foundation model safety.

3. OpenAI Launches GPT-5
Source: TechCrunch
OpenAI released its most capable model yet, claiming state-of-the-art results across all benchmarks.
"""

SAMPLE_REDDIT_CONTENT = """
1. Why is everyone sleeping on the new AI regulation bill?
Subreddit: r/technology
Score: 4200
Comments: 312
Description: Top comment: "This is the most important tech legislation in a decade."

2. GPT-5 first impressions — actually impressed
Subreddit: r/MachineLearning
Score: 8900
Comments: 754
Description: Community members noted significant improvements in reasoning tasks.
"""


def _make_mcp_result(text: str) -> Any:
    """Build a minimal fake MCP tool result."""
    item = SimpleNamespace(text=text)
    return SimpleNamespace(content=[item])


def _make_mcp_result_no_text(raw: str) -> Any:
    """MCP result whose content item has no .text attribute (str fallback)."""
    item = raw  # plain string, not SimpleNamespace
    return SimpleNamespace(content=[item])


# ---------------------------------------------------------------------------
# 1. URL builder tests — Google News
# ---------------------------------------------------------------------------

class TestBuildGoogleNewsUrl:
    def test_contains_base(self):
        url = build_google_news_url("bitcoin")
        assert url.startswith(GOOGLE_NEWS_BASE)

    def test_query_encoded(self):
        url = build_google_news_url("artificial intelligence")
        assert "artificial+intelligence" in url or "artificial%20intelligence" in url

    def test_default_days_back(self):
        url = build_google_news_url("bitcoin")
        assert f"when%3A{DAYS_BACK}d" in url or f"when:{DAYS_BACK}d" in url.lower()

    def test_custom_days_back(self):
        url = build_google_news_url("bitcoin", days_back=3)
        assert "when%3A3d" in url or "when:3d" in url.lower()

    def test_locale_params_present(self):
        url = build_google_news_url("bitcoin")
        assert "hl=en-US" in url
        assert "gl=US" in url

    def test_special_characters_encoded(self):
        url = build_google_news_url("C++ programming")
        assert " " not in url
        assert "C++" in url or "C%2B%2B" in url

    def test_empty_query(self):
        url = build_google_news_url("")
        assert url.startswith(GOOGLE_NEWS_BASE)


class TestBuildNewsUrls:
    def test_returns_dict_for_each_topic(self):
        topics = ["bitcoin", "AI", "climate"]
        result = build_news_urls(topics)
        assert set(result.keys()) == set(topics)

    def test_each_value_is_valid_url(self):
        result = build_news_urls(["python"])
        assert result["python"].startswith("https://")

    def test_empty_list(self):
        assert build_news_urls([]) == {}

    def test_custom_days_back_propagated(self):
        result = build_news_urls(["AI"], days_back=2)
        assert "when%3A2d" in result["AI"] or "when:2d" in result["AI"].lower()


# ---------------------------------------------------------------------------
# 2. URL builder tests — Reddit
# ---------------------------------------------------------------------------

class TestBuildRedditSearchUrl:
    def test_contains_base(self):
        url = build_reddit_search_url("python")
        assert url.startswith(REDDIT_SEARCH_BASE)

    def test_query_encoded(self):
        url = build_reddit_search_url("machine learning")
        assert "machine+learning" in url or "machine%20learning" in url

    def test_default_time_filter_month(self):
        # REDDIT_DAYS_BACK=14 → t=month
        url = build_reddit_search_url("python")
        assert "t=month" in url

    @pytest.mark.parametrize("days,expected_t", [
        (1,   "t=hour"),
        (7,   "t=week"),
        (14,  "t=month"),
        (30,  "t=month"),
        (90,  "t=year"),
        (365, "t=year"),
        (400, "t=all"),
    ])
    def test_time_filter_mapping(self, days, expected_t):
        url = build_reddit_search_url("test", days_back=days)
        assert expected_t in url

    def test_default_sort_top(self):
        url = build_reddit_search_url("test")
        assert "sort=top" in url

    def test_custom_sort(self):
        url = build_reddit_search_url("test", sort="new")
        assert "sort=new" in url

    def test_type_link_present(self):
        url = build_reddit_search_url("test")
        assert "type=link" in url


class TestBuildRedditSearchUrls:
    def test_returns_dict_for_each_topic(self):
        topics = ["AI", "gaming", "finance"]
        result = build_reddit_search_urls(topics)
        assert set(result.keys()) == set(topics)

    def test_empty_list(self):
        assert build_reddit_search_urls([]) == {}

    def test_custom_sort_propagated(self):
        result = build_reddit_search_urls(["AI"], sort="new")
        assert "sort=new" in result["AI"]


# ---------------------------------------------------------------------------
# 3. scrape_url_with_firecrawl
# ---------------------------------------------------------------------------

class TestScrapeUrlWithFirecrawl:
    @pytest.mark.asyncio
    async def test_happy_path_returns_dict(self):
        session = AsyncMock()
        session.call_tool.return_value = _make_mcp_result("# Article content here")

        result = await scrape_url_with_firecrawl(session, "https://example.com", "AI")

        assert result["topic"] == "AI"
        assert result["url"] == "https://example.com"
        assert result["content"] == "# Article content here"
        assert "scraped_at" in result

    @pytest.mark.asyncio
    async def test_scraped_at_is_iso_format(self):
        session = AsyncMock()
        session.call_tool.return_value = _make_mcp_result("content")

        result = await scrape_url_with_firecrawl(session, "https://x.com", "test")
        # Should parse without error
        datetime.fromisoformat(result["scraped_at"])

    @pytest.mark.asyncio
    async def test_fallback_to_str_when_no_text_attr(self):
        session = AsyncMock()
        session.call_tool.return_value = _make_mcp_result_no_text("raw string content")

        result = await scrape_url_with_firecrawl(session, "https://x.com", "test")
        assert "raw string content" in result["content"]

    @pytest.mark.asyncio
    async def test_empty_content_raises_news_api_error(self):
        session = AsyncMock()
        empty = SimpleNamespace(content=[])
        session.call_tool.return_value = empty

        with pytest.raises(NewsAPIError, match="Empty response"):
            await scrape_url_with_firecrawl(session, "https://x.com", "test")

    @pytest.mark.asyncio
    async def test_none_content_raises_news_api_error(self):
        session = AsyncMock()
        none_result = SimpleNamespace(content=None)
        session.call_tool.return_value = none_result

        with pytest.raises(NewsAPIError):
            await scrape_url_with_firecrawl(session, "https://x.com", "test")

    @pytest.mark.asyncio
    async def test_timeout_raises_news_api_error(self):
        session = AsyncMock()
        session.call_tool.side_effect = asyncio.TimeoutError()

        with pytest.raises(NewsAPIError, match="Timeout"):
            await scrape_url_with_firecrawl(session, "https://x.com", "test", timeout=0.001)

    @pytest.mark.asyncio
    async def test_rate_limit_in_exception_raises_news_api_error(self):
        session = AsyncMock()
        session.call_tool.side_effect = Exception("429 rate limit exceeded")

        with pytest.raises(NewsAPIError, match="Rate-limited"):
            await scrape_url_with_firecrawl(session, "https://x.com", "test")

    @pytest.mark.asyncio
    async def test_generic_exception_raises_news_scraper_error(self):
        session = AsyncMock()
        session.call_tool.side_effect = Exception("connection refused")

        with pytest.raises(NewsScraperError):
            await scrape_url_with_firecrawl(session, "https://x.com", "test")

    @pytest.mark.asyncio
    async def test_custom_timeout_passed_to_wait_for(self):
        """Ensure the timeout parameter is actually used (not just declared)."""
        session = AsyncMock()

        async def slow_call(*args, **kwargs):
            await asyncio.sleep(5)
            return _make_mcp_result("content")

        session.call_tool.side_effect = slow_call

        with pytest.raises(NewsAPIError, match="Timeout"):
            await scrape_url_with_firecrawl(
                session, "https://x.com", "test", timeout=0.05
            )


# ---------------------------------------------------------------------------
# 4. extract_articles_from_content
# ---------------------------------------------------------------------------

class TestExtractArticlesFromContent:
    @pytest.mark.asyncio
    async def test_returns_list(self):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_NEWS_CONTENT

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await extract_articles_from_content(SAMPLE_NEWS_CONTENT, "AI")

        assert isinstance(result, list)

    @pytest.mark.asyncio
    async def test_extracts_titles(self):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_NEWS_CONTENT

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await extract_articles_from_content(SAMPLE_NEWS_CONTENT, "AI")

        titles = [a.get("title", "") for a in result]
        assert any("AI" in t or "GPT" in t or "Tech" in t for t in titles)

    @pytest.mark.asyncio
    async def test_respects_max_articles(self):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_NEWS_CONTENT

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await extract_articles_from_content(
                SAMPLE_NEWS_CONTENT, "AI", max_articles=2
            )

        assert len(result) <= 2

    @pytest.mark.asyncio
    async def test_fallback_on_model_error(self):
        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(side_effect=Exception("LLM down"))
            result = await extract_articles_from_content("some content", "AI")

        assert len(result) == 1
        assert "AI" in result[0]["title"]

    @pytest.mark.asyncio
    async def test_content_truncated_to_limit(self):
        """Verify oversized content is handled without error."""
        huge_content = "x" * (CONTENT_CHAR_LIMIT * 3)
        mock_response = MagicMock()
        mock_response.content = "1. Some Article\nSource: Reuters\nA description."

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await extract_articles_from_content(huge_content, "AI")

        assert isinstance(result, list)


# ---------------------------------------------------------------------------
# 5. summarize_articles_to_script
# ---------------------------------------------------------------------------

class TestSummarizeArticlesToScript:
    @pytest.mark.asyncio
    async def test_empty_articles_returns_fallback(self):
        result = await summarize_articles_to_script([], "AI")
        assert "No recent news articles" in result
        assert "AI" in result

    @pytest.mark.asyncio
    async def test_returns_string(self):
        articles = [
            {"title": "AI law passes", "source": "Reuters", "description": "Details here."}
        ]
        mock_response = MagicMock()
        mock_response.content = "The Senate passed landmark AI legislation today."

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await summarize_articles_to_script(articles, "AI")

        assert isinstance(result, str)
        assert len(result) > 0

    @pytest.mark.asyncio
    async def test_model_error_returns_fallback_string(self):
        articles = [{"title": "Some news", "source": "BBC"}]

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(side_effect=Exception("API error"))
            result = await summarize_articles_to_script(articles, "AI")

        assert "unavailable" in result.lower() or "error" in result.lower()

    @pytest.mark.asyncio
    async def test_fallback_respects_days_back_param(self):
        result = await summarize_articles_to_script([], "crypto", days_back=30)
        assert "30" in result


# ---------------------------------------------------------------------------
# 6. extract_reddit_posts_from_content
# ---------------------------------------------------------------------------

class TestExtractRedditPostsFromContent:
    @pytest.mark.asyncio
    async def test_returns_list(self):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_REDDIT_CONTENT

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await extract_reddit_posts_from_content(
                SAMPLE_REDDIT_CONTENT, "AI"
            )

        assert isinstance(result, list)

    @pytest.mark.asyncio
    async def test_extracts_subreddit(self):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_REDDIT_CONTENT

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await extract_reddit_posts_from_content(
                SAMPLE_REDDIT_CONTENT, "AI"
            )

        subreddits = [p.get("subreddit", "") for p in result]
        assert any("r/" in s for s in subreddits)

    @pytest.mark.asyncio
    async def test_respects_max_posts(self):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_REDDIT_CONTENT

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await extract_reddit_posts_from_content(
                SAMPLE_REDDIT_CONTENT, "AI", max_posts=1
            )

        assert len(result) <= 1

    @pytest.mark.asyncio
    async def test_fallback_on_model_error(self):
        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(side_effect=Exception("LLM down"))
            result = await extract_reddit_posts_from_content("content", "AI")

        assert len(result) == 1
        assert "AI" in result[0]["title"]


# ---------------------------------------------------------------------------
# 7. summarize_reddit_posts
# ---------------------------------------------------------------------------

class TestSummarizeRedditPosts:
    @pytest.mark.asyncio
    async def test_empty_posts_returns_fallback(self):
        result = await summarize_reddit_posts([], "AI")
        assert "No Reddit discussions" in result
        assert "AI" in result

    @pytest.mark.asyncio
    async def test_returns_string(self):
        posts = [
            {
                "title": "GPT-5 first impressions",
                "subreddit": "r/MachineLearning",
                "score": "9000",
                "num_comments": "800",
                "description": "Very impressive results.",
            }
        ]
        mock_response = MagicMock()
        mock_response.content = "Online discussions about GPT-5 have been overwhelmingly positive."

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(return_value=mock_response)
            result = await summarize_reddit_posts(posts, "AI")

        assert isinstance(result, str)
        assert len(result) > 0

    @pytest.mark.asyncio
    async def test_model_error_returns_fallback_string(self):
        posts = [{"title": "Test post", "subreddit": "r/test"}]

        with patch("utils._MODEL") as mock_model:
            mock_model.ainvoke = AsyncMock(side_effect=Exception("API error"))
            result = await summarize_reddit_posts(posts, "AI")

        assert "unavailable" in result.lower() or "error" in result.lower()

    @pytest.mark.asyncio
    async def test_fallback_respects_days_back_param(self):
        result = await summarize_reddit_posts([], "crypto", days_back=7)
        assert "7" in result


# ---------------------------------------------------------------------------
# 8. NewsScraper.scrape_news — unit (MCP fully mocked)
# ---------------------------------------------------------------------------

class TestNewsScraperUnit:
    @pytest.mark.asyncio
    async def test_returns_news_analysis_key(self):
        scraper = NewsScraper()

        with (
            patch("news_scraper.stdio_client") as mock_stdio,
            patch("news_scraper.scrape_url_with_firecrawl") as mock_scrape,
            patch("news_scraper.extract_articles_from_content") as mock_extract,
            patch("news_scraper.summarize_articles_to_script") as mock_summarize,
        ):
            # Wire up async context managers
            mock_session = AsyncMock()
            mock_stdio.return_value.__aenter__ = AsyncMock(
                return_value=(AsyncMock(), AsyncMock())
            )
            mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)

            mock_cm = MagicMock()
            mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
            mock_cm.__aexit__ = AsyncMock(return_value=False)

            with patch("news_scraper.ClientSession", return_value=mock_cm):
                mock_scrape.return_value = {
                    "content": "# News content",
                    "url": "https://news.google.com",
                    "topic": "AI",
                    "scraped_at": datetime.utcnow().isoformat(),
                }
                mock_extract.return_value = [{"title": "AI news", "source": "Reuters"}]
                mock_summarize.return_value = "AI is advancing rapidly."

                result = await scraper.scrape_news(["AI"])

        assert "news_analysis" in result

    @pytest.mark.asyncio
    async def test_error_per_topic_captured_gracefully(self):
        scraper = NewsScraper()

        with (
            patch("news_scraper.stdio_client") as mock_stdio,
            patch("news_scraper.scrape_url_with_firecrawl", side_effect=Exception("boom")),
        ):
            mock_stdio.return_value.__aenter__ = AsyncMock(
                return_value=(AsyncMock(), AsyncMock())
            )
            mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)

            mock_cm = MagicMock()
            mock_session = AsyncMock()
            mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
            mock_cm.__aexit__ = AsyncMock(return_value=False)

            with patch("news_scraper.ClientSession", return_value=mock_cm):
                result = await scraper.scrape_news(["AI"])

        assert "Error processing" in result["news_analysis"]["AI"]

    @pytest.mark.asyncio
    async def test_multiple_topics_all_present(self):
        topics = ["AI", "bitcoin", "climate"]
        scraper = NewsScraper()

        with (
            patch("news_scraper.stdio_client") as mock_stdio,
            patch("news_scraper.scrape_url_with_firecrawl") as mock_scrape,
            patch("news_scraper.extract_articles_from_content") as mock_extract,
            patch("news_scraper.summarize_articles_to_script") as mock_summarize,
            patch("news_scraper.asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_stdio.return_value.__aenter__ = AsyncMock(
                return_value=(AsyncMock(), AsyncMock())
            )
            mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)

            mock_cm = MagicMock()
            mock_session = AsyncMock()
            mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
            mock_cm.__aexit__ = AsyncMock(return_value=False)

            with patch("news_scraper.ClientSession", return_value=mock_cm):
                mock_scrape.return_value = {
                    "content": "content", "url": "u", "topic": "t",
                    "scraped_at": datetime.utcnow().isoformat(),
                }
                mock_extract.return_value = [{"title": "headline"}]
                mock_summarize.return_value = "Summary text."

                result = await scraper.scrape_news(topics)

        assert set(result["news_analysis"].keys()) == set(topics)


# ---------------------------------------------------------------------------
# 9. RedditScraper.scrape_reddit — unit (MCP fully mocked)
# ---------------------------------------------------------------------------

class TestRedditScraperUnit:
    @pytest.mark.asyncio
    async def test_returns_reddit_analysis_key(self):
        scraper = RedditScraper()

        with (
            patch("reddit_scraper.stdio_client") as mock_stdio,
            patch("reddit_scraper.scrape_url_with_firecrawl") as mock_scrape,
            patch("reddit_scraper.extract_reddit_posts_from_content") as mock_extract,
            patch("reddit_scraper.summarize_reddit_posts") as mock_summarize,
        ):
            mock_stdio.return_value.__aenter__ = AsyncMock(
                return_value=(AsyncMock(), AsyncMock())
            )
            mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)

            mock_cm = MagicMock()
            mock_session = AsyncMock()
            mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
            mock_cm.__aexit__ = AsyncMock(return_value=False)

            with patch("reddit_scraper.ClientSession", return_value=mock_cm):
                mock_scrape.return_value = {
                    "content": "# Reddit content",
                    "url": "https://reddit.com/search",
                    "topic": "AI",
                    "scraped_at": datetime.utcnow().isoformat(),
                }
                mock_extract.return_value = [
                    {"title": "GPT-5 impressions", "subreddit": "r/ML"}
                ]
                mock_summarize.return_value = "Reddit is excited about GPT-5."

                result = await scraper.scrape_reddit(["AI"])

        assert "reddit_analysis" in result

    @pytest.mark.asyncio
    async def test_error_per_topic_captured_gracefully(self):
        scraper = RedditScraper()

        with (
            patch("reddit_scraper.stdio_client") as mock_stdio,
            patch(
                "reddit_scraper.scrape_url_with_firecrawl",
                side_effect=Exception("network error"),
            ),
        ):
            mock_stdio.return_value.__aenter__ = AsyncMock(
                return_value=(AsyncMock(), AsyncMock())
            )
            mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)

            mock_cm = MagicMock()
            mock_session = AsyncMock()
            mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
            mock_cm.__aexit__ = AsyncMock(return_value=False)

            with patch("reddit_scraper.ClientSession", return_value=mock_cm):
                result = await scraper.scrape_reddit(["AI"])

        assert "Error processing" in result["reddit_analysis"]["AI"]

    @pytest.mark.asyncio
    async def test_multiple_topics_all_present(self):
        topics = ["AI", "bitcoin", "gaming"]
        scraper = RedditScraper()

        with (
            patch("reddit_scraper.stdio_client") as mock_stdio,
            patch("reddit_scraper.scrape_url_with_firecrawl") as mock_scrape,
            patch("reddit_scraper.extract_reddit_posts_from_content") as mock_extract,
            patch("reddit_scraper.summarize_reddit_posts") as mock_summarize,
            patch("reddit_scraper.asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_stdio.return_value.__aenter__ = AsyncMock(
                return_value=(AsyncMock(), AsyncMock())
            )
            mock_stdio.return_value.__aexit__ = AsyncMock(return_value=False)

            mock_cm = MagicMock()
            mock_session = AsyncMock()
            mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
            mock_cm.__aexit__ = AsyncMock(return_value=False)

            with patch("reddit_scraper.ClientSession", return_value=mock_cm):
                mock_scrape.return_value = {
                    "content": "content", "url": "u", "topic": "t",
                    "scraped_at": datetime.utcnow().isoformat(),
                }
                mock_extract.return_value = [{"title": "Post title"}]
                mock_summarize.return_value = "Sentiment summary."

                result = await scraper.scrape_reddit(topics)

        assert set(result["reddit_analysis"].keys()) == set(topics)


# ---------------------------------------------------------------------------
# 10. Integration tests — skipped unless API keys present
# ---------------------------------------------------------------------------

@pytest.mark.integration
class TestNewsScraperIntegration:
    """Requires FIRECRAWL_API_KEY and OPENAI_API_KEY env vars."""

    @pytest.mark.asyncio
    async def test_live_scrape_returns_non_empty_summary(self):
        import os
        if not os.getenv("FIRECRAWL_API_KEY") or not os.getenv("OPENAI_API_KEY"):
            pytest.skip("API keys not set")

        scraper = NewsScraper()
        result = await scraper.scrape_news(["artificial intelligence"])

        assert "news_analysis" in result
        summary = result["news_analysis"].get("artificial intelligence", "")
        assert len(summary) > 50


@pytest.mark.integration
class TestRedditScraperIntegration:
    """Requires FIRECRAWL_API_KEY and OPENAI_API_KEY env vars."""

    @pytest.mark.asyncio
    async def test_live_scrape_returns_non_empty_summary(self):
        import os
        if not os.getenv("FIRECRAWL_API_KEY") or not os.getenv("OPENAI_API_KEY"):
            pytest.skip("API keys not set")

        scraper = RedditScraper()
        result = await scraper.scrape_reddit(["artificial intelligence"])

        assert "reddit_analysis" in result
        summary = result["reddit_analysis"].get("artificial intelligence", "")
        assert len(summary) > 50