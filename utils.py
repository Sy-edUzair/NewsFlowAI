import os
import asyncio
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List
from urllib.parse import quote_plus

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage
from mcp import ClientSession
from openai import OpenAI

load_dotenv()

GOOGLE_NEWS_BASE = "https://news.google.com/search"
REDDIT_SEARCH_BASE = "https://www.reddit.com/search"
MAX_ARTICLES_PER_TOPIC = 20
DAYS_BACK = 7
CONTENT_CHAR_LIMIT = 8_000
MAX_POSTS_PER_TOPIC = 10
REDDIT_DAYS_BACK = 14

AUDIO_DIR = Path("audio")
AUDIO_DIR.mkdir(exist_ok=True)

_MODEL = ChatOpenAI(model="gpt-4o-mini", temperature=0.4)


class NewsScraperError(Exception):
    """Base exception for news scraper errors."""


class NewsAPIError(NewsScraperError):
    """Raised when the news API / MCP returns an error."""

# URL helpers
def build_google_news_url(query: str, days_back: int = DAYS_BACK) -> str:
    """
    Build a Google News search URL with a recency filter.

    Args:
        query:     Search term.
        days_back: How many days back to filter results (default: 7).

    Returns:
        Fully-formed Google News search URL.
    """
    encoded = quote_plus(f"{query} when:{days_back}d")
    return f"{GOOGLE_NEWS_BASE}?q={encoded}&hl=en-US&gl=US&ceid=US:en"


def build_news_urls(topics: List[str], days_back: int = DAYS_BACK) -> Dict[str, str]:
    """
    Build Google News URLs for a list of topics.

    Args:
        topics:    List of search terms.
        days_back: Recency filter passed to :func:`build_google_news_url`.

    Returns:
        Mapping of topic → URL.
    """
    return {topic: build_google_news_url(topic, days_back) for topic in topics}


# Firecrawl MCP scraping
async def scrape_url_with_firecrawl(session: ClientSession,url: str,topic: str,timeout: float = 30.0) -> Dict[str, Any]:
    """
    Scrape a single URL via the Firecrawl MCP session.

    Args:
        session: Active MCP :class:`ClientSession`.
        url:     Target URL to scrape.
        topic:   Human-readable label stored in the returned dict.
        timeout: Per-request timeout in seconds.

    Returns:
        Dict with keys ``url``, ``content``, ``topic``, ``scraped_at``.

    Raises:
        NewsAPIError:     On timeout or rate-limit responses.
        NewsScraperError: On any other scraping failure.
    """
    try:
        result = await asyncio.wait_for(
            session.call_tool(
                "firecrawl_scrape",
                arguments={
                    "url": url,
                    "formats": ["markdown"],
                    "onlyMainContent": True,
                },
            ),
            timeout=timeout,
        )

        if not (hasattr(result, "content") and result.content):
            raise NewsAPIError("Empty response from Firecrawl MCP")

        content = (
            result.content[0].text
            if hasattr(result.content[0], "text")
            else str(result.content[0])
        )

        return {
            "url": url,
            "content": content,
            "topic": topic,
            "scraped_at": datetime.utcnow().isoformat(),
        }

    except asyncio.TimeoutError:
        raise NewsAPIError(f"Timeout scraping topic: '{topic}'")
    except NewsAPIError:
        raise
    except Exception as exc:
        if "rate limit" in str(exc).lower():
            await asyncio.sleep(10)
            raise NewsAPIError(f"Rate-limited while scraping '{topic}'")
        raise NewsScraperError(f"Firecrawl error for '{topic}': {exc}") from exc


# Article extraction
async def extract_articles_from_content(content: str,topic: str, max_articles: int = MAX_ARTICLES_PER_TOPIC ) -> List[Dict[str, Any]]:
    """
    Use an LLM to extract structured article metadata from raw scraped content.

    Args:
        content:      Raw markdown/text returned by Firecrawl.
        topic:        Topic label used in the extraction prompt.
        max_articles: Maximum number of articles to return.

    Returns:
        List of dicts with keys ``title``, ``source``, and ``description``.
        Falls back to a single-item list containing a raw content snippet on
        parsing failure.
    """
    prompt = (
        f"Analyze this Google News search results page for '{topic}' and extract "
        f"up to {max_articles} articles.\n\n"
        f"Content:\n{content[:CONTENT_CHAR_LIMIT]}\n\n"
        "For each article provide:\n"
        "1. Headline / title\n"
        "2. News source\n"
        "3. Brief description (if available)\n\n"
        "Format as a numbered list with clear separation. "
        "Focus on the most relevant and recent articles only."
    )

    try:
        response = await _MODEL.ainvoke(prompt)
        extracted = response.content

        articles: List[Dict[str, Any]] = []
        current: Dict[str, Any] = {}

        for raw_line in extracted.split("\n"):
            line = raw_line.strip()
            if not line:
                if current:
                    articles.append(current)
                    current = {}
                continue

            # Detect numbered list entries (supports up to 99 articles)
            if line[:2].rstrip(".").isdigit() and "." in line[:3]:
                if current:
                    articles.append(current)
                current = {"title": line.split(".", 1)[1].strip()}
            elif "source" in line.lower() and ":" in line:
                current["source"] = line.split(":", 1)[1].strip()
            elif current and "title" in current and "description" not in current:
                current["description"] = line

        if current:
            articles.append(current)

        return articles[:max_articles]

    except Exception:
        return [{"title": f"Articles about {topic}", "content": content[:500]}]


# Article summarisation → broadcast script
async def summarize_articles_to_script(articles: List[Dict[str, Any]], topic: str, days_back: int = DAYS_BACK ) -> str:
    """
    Summarise a list of extracted articles into a TTS-ready broadcast script.

    Args:
        articles:  Output of :func:`extract_articles_from_content`.
        topic:     Topic label used in the prompt.
        days_back: Used in the fallback message when no articles are found.

    Returns:
        Broadcast-ready plain-text script, or a graceful fallback message.
    """
    if not articles:
        return f"No recent news articles found for '{topic}' in the past {days_back} days."

    articles_text = "\n\n".join(
        f"Article {i + 1}:\n"
        f"Title: {a.get('title', 'N/A')}\n"
        f"Source: {a.get('source', 'Unknown')}\n"
        f"Description: {a.get('description', 'N/A')}"
        for i, a in enumerate(articles)
    )

    prompt = (
        f"You are a professional news editor. Summarize these news articles about "
        f"'{topic}' into a clean, TTS-friendly broadcast script.\n\n"
        f"Articles:\n{articles_text}\n\n"
        "Guidelines:\n"
        "- Natural spoken language suitable for audio narration\n"
        "- Journalistic objectivity and professionalism\n"
        "- No special characters, markdown, or formatting\n"
        "- Start directly with the content — no preamble\n"
        "- Concise: 60-90 seconds when read aloud\n"
        "- Use transitions like 'According to reports...' or 'Meanwhile...'\n\n"
        "Write the broadcast script:"
    )

    try:
        response = await _MODEL.ainvoke(prompt)
        return response.content
    except Exception as exc:
        return f"Summarisation unavailable for '{topic}': {exc}"
    

# Reddit URL helpers
def build_reddit_search_url(query: str,days_back: int = REDDIT_DAYS_BACK, sort: str = "top") -> str:
    """
    Build a Reddit search URL filtered by recency and sorted by relevance.

    Args:
        query:     Search term.
        days_back: Restrict results to this many days back.
                   Maps to Reddit's ``t`` param: ≤1 → hour, ≤7 → week,
                   ≤30 → month, ≤365 → year, else → all.
        sort:      Reddit sort order (``top``, ``new``, ``relevance``).

    Returns:
        Fully-formed Reddit search URL.
    """
    if days_back <= 1:
        time_filter = "hour"
    elif days_back <= 7:
        time_filter = "week"
    elif days_back <= 30:
        time_filter = "month"
    elif days_back <= 365:
        time_filter = "year"
    else:
        time_filter = "all"

    encoded = quote_plus(query)
    return (
        f"{REDDIT_SEARCH_BASE}/?q={encoded}"
        f"&sort={sort}&t={time_filter}&type=link"
    )


def build_reddit_search_urls(topics: List[str], days_back: int = REDDIT_DAYS_BACK, sort: str = "top") -> Dict[str, str]:
    """
    Build Reddit search URLs for a list of topics.

    Args:
        topics:    List of search terms.
        days_back: Recency filter passed to :func:`build_reddit_search_url`.
        sort:      Reddit sort order.

    Returns:
        Mapping of topic → URL.
    """
    return {
        topic: build_reddit_search_url(topic, days_back, sort)
        for topic in topics
    }


# Reddit post extraction
async def extract_reddit_posts_from_content(content: str, topic: str,max_posts: int = MAX_POSTS_PER_TOPIC ) -> List[Dict[str, Any]]:
    """
    Use an LLM to extract structured post metadata from raw Reddit search content.

    Args:
        content:   Raw markdown/text returned by Firecrawl.
        topic:     Topic label used in the extraction prompt.
        max_posts: Maximum number of posts to return.

    Returns:
        List of dicts with keys ``title``, ``subreddit``, ``score``,
        ``num_comments``, and ``description``. Falls back to a single-item
        list containing a raw content snippet on parsing failure.
    """
    prompt = (
        f"Analyze this Reddit search results page for '{topic}' and extract "
        f"up to {max_posts} posts.\n\n"
        f"Content:\n{content[:CONTENT_CHAR_LIMIT]}\n\n"
        "For each post provide:\n"
        "1. Post title\n"
        "2. Subreddit (e.g. r/technology)\n"
        "3. Score / upvotes (if visible)\n"
        "4. Number of comments (if visible)\n"
        "5. Brief description or top comment snippet (if available)\n\n"
        "Format as a numbered list with clear separation between posts. "
        "Focus on the most relevant and recent posts only."
    )

    try:
        response = await _MODEL.ainvoke(prompt)
        extracted = response.content

        posts: List[Dict[str, Any]] = []
        current: Dict[str, Any] = {}

        for raw_line in extracted.split("\n"):
            line = raw_line.strip()
            if not line:
                if current:
                    posts.append(current)
                    current = {}
                continue

            # Detect numbered list entries
            if line[:2].rstrip(".").isdigit() and "." in line[:3]:
                if current:
                    posts.append(current)
                current = {"title": line.split(".", 1)[1].strip()}
            elif "subreddit" in line.lower() and ":" in line:
                current["subreddit"] = line.split(":", 1)[1].strip()
            elif "score" in line.lower() and ":" in line:
                current["score"] = line.split(":", 1)[1].strip()
            elif "comment" in line.lower() and ":" in line:
                current["num_comments"] = line.split(":", 1)[1].strip()
            elif current and "title" in current and "description" not in current:
                current["description"] = line

        if current:
            posts.append(current)

        return posts[:max_posts]

    except Exception:
        return [{"title": f"Reddit posts about {topic}", "content": content[:500]}]


# Reddit summarisation → broadcast-ready sentiment report
async def summarize_reddit_posts(posts: List[Dict[str, Any]], topic: str,days_back: int = REDDIT_DAYS_BACK ) -> str:
    """
    Summarise extracted Reddit posts into a TTS-ready sentiment report.

    Args:
        posts:     Output of :func:`extract_reddit_posts_from_content`.
        topic:     Topic label used in the prompt.
        days_back: Used in the fallback message when no posts are found.

    Returns:
        Broadcast-ready plain-text sentiment summary, or a graceful fallback.
    """
    if not posts:
        return (
            f"No Reddit discussions found for '{topic}' "
            f"in the past {days_back} days."
        )

    posts_text = "\n\n".join(
        f"Post {i + 1}:\n"
        f"Title: {p.get('title', 'N/A')}\n"
        f"Subreddit: {p.get('subreddit', 'Unknown')}\n"
        f"Score: {p.get('score', 'N/A')}\n"
        f"Comments: {p.get('num_comments', 'N/A')}\n"
        f"Description: {p.get('description', 'N/A')}"
        for i, p in enumerate(posts)
    )

    prompt = (
        f"You are a social media analyst. Summarize these Reddit posts about "
        f"'{topic}' into a clean, TTS-friendly broadcast segment.\n\n"
        f"Posts:\n{posts_text}\n\n"
        "Guidelines:\n"
        "- Identify the main discussion points and recurring themes\n"
        "- Highlight key opinions and notable community reactions\n"
        "- Quote 1-2 interesting post titles or comments without mentioning usernames\n"
        "- State the overall sentiment clearly (positive / neutral / negative)\n"
        "- Natural spoken language — no markdown, no special characters\n"
        "- Start directly with content, no preamble\n"
        "- Keep it concise: 45-75 seconds when read aloud\n"
        "- Use transitions like 'Online discussions reveal...' or 'Community members noted...'\n\n"
        "Write the broadcast segment:"
    )

    try:
        response = await _MODEL.ainvoke(prompt)
        return response.content
    except Exception as exc:
        return f"Summarisation unavailable for '{topic}': {exc}"



# Final broadcast script generation (multi-source)
def generate_broadcast_news(api_key: str, news_data: Dict[str, Any],reddit_data: Dict[str, Any],topics: List[str] ) -> str:
    """
    Combine news and Reddit summaries into a single broadcast news script.

    Args:
        api_key:     OpenAI API key.
        news_data:   Dict with key ``news_analysis`` → topic → summary str.
        reddit_data: Dict with key ``reddit_analysis`` → topic → summary str.
        topics:      Ordered list of topics to include.

    Returns:
        TTS-ready multi-topic broadcast script.
    """
    system_prompt = (
        "You are broadcast_news_writer, a professional virtual news reporter. "
        "Generate natural, TTS-ready news reports using available sources.\n\n"
        "For each topic, structure based on available data:\n"
        "- If news exists: 'According to official reports...' + summary\n"
        "- If Reddit exists: 'Online discussions on Reddit reveal...' + summary\n"
        "- If both exist: present news first, then Reddit reactions\n\n"
        "Formatting rules:\n"
        "- Start directly with the content — NO introductions\n"
        "- 60-120 seconds of audio per topic\n"
        "- Natural speech transitions\n"
        "- 1-2 short Reddit quotes when available\n"
        "- Neutral tone; highlight key sentiments\n"
        "- End with 'To wrap up this segment...' summary\n\n"
        "Write in full paragraphs optimised for speech synthesis. No markdown."
    )

    topic_blocks = []
    for topic in topics:
        news_content = (news_data or {}).get("news_analysis", {}).get(topic, "")
        reddit_content = (reddit_data or {}).get("reddit_analysis", {}).get(topic, "")
        context = []
        if news_content:
            context.append(f"OFFICIAL NEWS CONTENT:\n{news_content}")
        if reddit_content:
            context.append(f"REDDIT DISCUSSION CONTENT:\n{reddit_content}")
        if context:
            topic_blocks.append(f"TOPIC: {topic}\n\n" + "\n\n".join(context))

    user_prompt = (
        "Create broadcast segments for these topics using available sources:\n\n"
        + "\n\n--- NEW TOPIC ---\n\n".join(topic_blocks)
    )

    llm = ChatOpenAI(model="gpt-4o-mini", api_key=api_key, temperature=0.3, max_tokens=4_000)
    response = llm.invoke([
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt),
    ])
    return response.content



# ---------------------------------------------------------------------------
# Text-to-speech
# ---------------------------------------------------------------------------

def text_to_audio_openai(text: str,voice: str = "alloy",model: str = "gpt-4o-mini-tts",output_dir: str = "audio",api_key: str = None ) -> str:
    """
    Convert text to speech via the OpenAI TTS API and save as an MP3 file.

    Args:
        text:       Input text to synthesise.
        voice:      Voice ID (alloy, echo, fable, onyx, nova, shimmer).
        model:      TTS model (``tts-1`` for speed, ``tts-1-hd`` for quality).
        output_dir: Directory where the MP3 will be saved.
        api_key:    OpenAI API key; falls back to ``OPENAI_API_KEY`` env var.

    Returns:
        Absolute path to the saved MP3 file.

    Raises:
        ValueError: If no API key is available.
        Exception:  On TTS generation or I/O failure.
    """
    api_key = api_key or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("OpenAI API key is required")

    os.makedirs(output_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filepath = os.path.join(output_dir, f"tts_{timestamp}.mp3")

    try:
        client = OpenAI(api_key=api_key)
        with client.audio.speech.with_streaming_response.create(
            model=model, voice=voice, input=text, response_format="mp3"
        ) as response:
            response.stream_to_file(filepath)
        return filepath
    except Exception as exc:
        raise Exception(f"OpenAI TTS error: {exc}") from exc