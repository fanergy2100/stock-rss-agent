import os
import json
import time
import requests
import xml.etree.ElementTree as ET

from mailer import send_report


# =========================
# 基础配置
# =========================

NOVITA_API_KEY = os.getenv("NOVITA_API_KEY", "").strip()
# Secret 未配置时 Actions 会传入空字符串，所以用 or 取默认值
NOVITA_MODEL = os.getenv("NOVITA_MODEL", "").strip() or "qwen/qwen-2.5-72b-instruct"

RELEVANCE_THRESHOLD = int(os.getenv("RELEVANCE_THRESHOLD", "6"))
MAX_SELECTED = int(os.getenv("MAX_SELECTED", "30"))

RSS_FEEDS = [
    "https://feeds.reuters.com/reuters/businessNews",
    "https://feeds.reuters.com/reuters/worldNews",
    "https://feeds.bloomberg.com/markets/news.rss",
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "https://www.wsj.com/xml/rss/3_7085.xml",
    "https://www.ft.com/rss/home",
    "https://www.investing.com/rss/news.rss",
    "https://finance.yahoo.com/news/rssindex",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
}


# =========================
# RSS 抓取
# =========================

def fetch_rss_items(feed_url):
    items = []

    try:
        response = requests.get(
            feed_url,
            headers=HEADERS,
            timeout=20
        )
        response.raise_for_status()

        root = ET.fromstring(response.content)

        # 兼容 RSS 2.0 和 Atom
        for item in root.findall(".//item"):
            title = item.findtext("title", default="").strip()
            link = item.findtext("link", default="").strip()
            description = item.findtext("description", default="").strip()
            pub_date = item.findtext("pubDate", default="").strip()

            if title:
                items.append({
                    "title": title,
                    "url": link,
                    "summary": clean_html(description),
                    "published": pub_date,
                    "source": feed_url,
                })

        for entry in root.findall(".//{http://www.w3.org/2005/Atom}entry"):
            title = entry.findtext("{http://www.w3.org/2005/Atom}title", default="").strip()
            link_node = entry.find("{http://www.w3.org/2005/Atom}link")
            link = link_node.attrib.get("href", "") if link_node is not None else ""
            summary = entry.findtext("{http://www.w3.org/2005/Atom}summary", default="").strip()
            published = entry.findtext("{http://www.w3.org/2005/Atom}published", default="").strip()

            if title:
                items.append({
                    "title": title,
                    "url": link,
                    "summary": clean_html(summary),
                    "published": published,
                    "source": feed_url,
                })

    except Exception as e:
        print(f"RSS 抓取失败：{feed_url}，错误：{type(e).__name__}: {e}")

    return items


def clean_html(text):
    if not text:
        return ""

    import re

    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def collect_all_news():
    all_items = []
    seen_urls = set()
    seen_titles = set()

    for feed_url in RSS_FEEDS:
        print(f"抓取 RSS：{feed_url}")
        items = fetch_rss_items(feed_url)

        for item in items:
            url = item.get("url", "")
            title = item.get("title", "")

            if url and url in seen_urls:
                continue
            if title and title in seen_titles:
                continue

            if url:
                seen_urls.add(url)
            if title:
                seen_titles.add(title)

            all_items.append(item)

    print(f"共抓取 {len(all_items)} 条资讯")
    return all_items


# =========================
# AI 相关性评分
# =========================

def score_news_with_ai(item):
    if not NOVITA_API_KEY:
        print("未配置 NOVITA_API_KEY，跳过 AI 评分")
        return 0, "NOVITA_API_KEY 未配置"

    title = item.get("title", "")
    summary = item.get("summary", "")[:1200]

    prompt = f"""
你是一名专业的全球市场研究分析师。请判断下面这条新闻是否与以下主题相关：
A股、港股、美股、中概股、宏观经济、利率、汇率、大宗商品、油气、黄金、银行、保险、房地产、半导体、人工智能、上市公司重大事件、高股息、价值投资、全球资本市场。

请只输出 JSON，不要输出其他内容：
{{
  "relevance_score": 0到10的整数,
  "reason": "简短说明"
}}

新闻标题：{title}
新闻摘要：{summary}
""".strip()

    try:
        response = requests.post(
            "https://api.novita.ai/v3/openai/chat/completions",
            headers={
                "Authorization": f"Bearer {NOVITA_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": NOVITA_MODEL,
                "messages": [
                    {
                        "role": "system",
                        "content": "你是严谨的金融资讯筛选助手，只输出合法 JSON。"
                    },
                    {
                        "role": "user",
                        "content": prompt
                    }
                ],
                "temperature": 0.1,
                "max_tokens": 300,
            },
            timeout=60,
        )

        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]

        score, reason = parse_score_json(content)
        return score, reason

    except Exception as e:
        print(f"AI 评分失败：{type(e).__name__}: {e}")
        return 0, str(e)


def parse_score_json(content):
    import re

    if not content:
        return 0, "空响应"

    match = re.search(r"\{.*\}", content, re.DOTALL)
    if not match:
        return 0, f"无法解析：{content[:200]}"

    try:
        result = json.loads(match.group(0))
        score = int(result.get("relevance_score", 0))
        reason = str(result.get("reason", ""))
        score = max(0, min(10, score))
        return score, reason
    except Exception as e:
        return 0, f"JSON 解析失败：{e}"


def filter_news(items):
    selected = []

    for index, item in enumerate(items, start=1):
        score, reason = score_news_with_ai(item)
        item["relevance_score"] = score
        item["ai_reason"] = reason

        print(f"分析第 {index}/{len(items)} 条：{item.get('title', '')}")
        print(f"相关性评分：{score}")

        if score >= RELEVANCE_THRESHOLD:
            selected.append(item)

        time.sleep(0.3)

    selected.sort(
        key=lambda x: x.get("relevance_score", 0),
        reverse=True
    )

    selected = selected[:MAX_SELECTED]
    print(f"最终入选 {len(selected)} 条资讯")
    return selected


# =========================
# JSON 保存
# =========================

def save_selected_news(selected):
    output_file = "selected_news.json"

    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(selected),
        "threshold": RELEVANCE_THRESHOLD,
        "news": selected,
    }

    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"已保存 {output_file}")
    return output_file


# =========================
# 邮件（QQ SMTP 优先，Resend 备用，见 mailer.py）
# =========================

def _build_text(selected):
    lines = []
    lines.append("Stock RSS Daily Brief")
    lines.append("")
    lines.append(f"Selected news: {len(selected)}")
    lines.append("")

    for i, item in enumerate(selected, start=1):
        title = item.get("title", "No title")
        summary = item.get("summary", "")
        url = item.get("url", "")
        score = item.get("relevance_score", "")
        reason = item.get("ai_reason", "")

        lines.append(f"{i}. {title}")
        if score != "":
            lines.append(f"   Relevance: {score}")
        if reason:
            lines.append(f"   Reason: {reason}")
        if summary:
            lines.append(f"   Summary: {summary}")
        if url:
            lines.append(f"   URL: {url}")
        lines.append("")

    return "\n".join(lines)


def send_email(selected):
    send_report("Stock RSS Daily Brief", text=_build_text(selected))


# =========================
# 主流程
# =========================

def main():
    print("开始抓取 RSS 资讯")
    all_news = collect_all_news()

    if not all_news:
        print("没有抓取到任何资讯")
        return

    selected = filter_news(all_news)
    save_selected_news(selected)

    email_failed = False

    try:
        send_email(selected)
    except Exception as e:
        email_failed = True
        print(f"邮件发送失败，但 selected_news.json 已保存：{e}")
        print("::warning::邮件发送失败，资讯 JSON 已保存为 Artifact")

    print("任务执行结束")

    # 即使邮件失败，也正常退出，避免 GitHub Actions 显示 exit code 1
    if email_failed:
        print("注意：邮件未发送成功，但资讯文件已生成")


if __name__ == "__main__":
    main()


