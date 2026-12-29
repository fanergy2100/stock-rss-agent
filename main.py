import os
import sys
import time
import smtplib
import requests
import feedparser
from email.mime.text import MIMEText
from email.header import Header

# =========================
# 环境变量读取
# =========================
NOVITA_API_KEY = os.getenv("NOVITA_API_KEY", "").strip()
GMAIL_USER = os.getenv("GMAIL_USER", "").strip()
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").strip()
TARGET_EMAIL = os.getenv("TARGET_EMAIL", "").strip()

# 诊断日志：不要打印完整密钥
print("NOVITA_API_KEY 是否存在：", bool(NOVITA_API_KEY))
if NOVITA_API_KEY:
    print("密钥前缀：", NOVITA_API_KEY[:6])
    print("密钥长度：", len(NOVITA_API_KEY))

# =========================
# 配置
# =========================
NOVITA_URL = "https://api.novita.ai/openai/v1/chat/completions"
MODEL = os.getenv("NOVITA_MODEL", "qwen/qwen-2.5-72b-instruct")
print("当前使用模型：", MODEL)
RSS_SOURCES = [
    {"name": "SCMP", "url": "https://www.scmp.com/rss/feed"},
    {"name": "CNBC", "url": "https://www.cnbc.com/id/100003114/device/rss/rss.html"},
    {"name": "MarketWatch", "url": "https://feeds.marketwatch.com/marketwatch/topstories/"},
    {"name": "Seeking Alpha", "url": "https://seekingalpha.com/feed.xml"},
    {"name": "TechCrunch", "url": "https://techcrunch.com/feed/"},
    {"name": "FT", "url": "https://www.ft.com/rss/home"},
]

MAX_ITEMS_PER_SOURCE = 50
AI_TIMEOUT = 90
AI_RETRY_TIMES = 3
AI_RETRY_SLEEP = 5
RSS_TIMEOUT = 30
RELEVANCE_THRESHOLD = 6

HEADERS = {
    "User-Agent": "Mozilla/5.0 (GitHub Actions RSS Agent; contact: your-email@example.com)"
}


def check_env():
    """检查必需环境变量。"""
    missing = []

    if not NOVITA_API_KEY:
        missing.append("NOVITA_API_KEY")
    if not GMAIL_USER:
        missing.append("GMAIL_USER")
    if not GMAIL_APP_PASSWORD:
        missing.append("GMAIL_APP_PASSWORD")
    if not TARGET_EMAIL:
        missing.append("TARGET_EMAIL")

    if missing:
        print("缺少以下环境变量：", ", ".join(missing))
        print("请在 GitHub Secrets 或工作流 env 中配置。")
        sys.exit(1)


def fetch_rss(source):
    """抓取单个 RSS 源。"""
    print(f"【源】{source}")

    try:
        response = requests.get(
            source["url"],
            headers=HEADERS,
            timeout=RSS_TIMEOUT
        )
        response.raise_for_status()
    except Exception as e:
        print(f"RSS 抓取失败：{source['name']}，错误：{e}")
        return []

    try:
        feed = feedparser.parse(response.content)
    except Exception as e:
        print(f"RSS 解析失败：{source['name']}，错误：{e}")
        return []

    items = []
    for entry in feed.entries[:MAX_ITEMS_PER_SOURCE]:
        title = getattr(entry, "title", "").strip()
        link = getattr(entry, "link", "").strip()
        summary = getattr(entry, "summary", "").strip()
        published = getattr(entry, "published", "").strip()

        if not title:
            continue

        items.append({
            "source": source["name"],
            "title": title,
            "link": link,
            "summary": summary[:1000],
            "published": published
        })

    print(f"共{len(items)}条资讯")
    return items


def call_novita(item):
    """调用 Novita 分析单条资讯，带重试和超时。"""
    prompt = f"""
你是一名专业的金融市场分析师。请判断下面这条资讯是否与以下主题高度相关：
港股、中概股、美股、油气、高股息、公募基金、社保基金、年金、A股周期、AI、半导体、自动化投研、宏观经济。

请只输出 JSON，不要输出额外文字，格式如下：
{{
  "relevance": 0到10的整数,
  "reason": "简短说明相关性理由",
  "summary": "用中文概括核心内容，不超过120字"
}}

资讯来源：{item['source']}
标题：{item['title']}
发布时间：{item.get('published', '')}
摘要：{item.get('summary', '')}
链接：{item['link']}
"""

    payload = {
        "model": MODEL,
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
        "temperature": 0.2,
        "max_tokens": 800
    }

    headers = {
        "Authorization": f"Bearer {NOVITA_API_KEY}",
        "Content-Type": "application/json"
    }

    last_error = None

    for attempt in range(1, AI_RETRY_TIMES + 1):
        try:
            response = requests.post(
                NOVITA_URL,
                headers=headers,
                json=payload,
                timeout=AI_TIMEOUT
            )

            if response.status_code == 401:
                print("AI分析失败：401 Unauthorized，密钥无效或未正确传入。")
                return None

            if response.status_code == 403:
                print("AI分析失败：403 Forbidden，可能没有模型调用权限或余额/权限受限。")
                return None

            if response.status_code == 404:
                print(f"AI分析失败：404 Not Found，模型可能不存在：{MODEL}")
                return None

            if response.status_code == 429:
                print(f"AI分析失败：429 限流，第{attempt}次重试。")
                time.sleep(AI_RETRY_SLEEP * attempt)
                continue

            response.raise_for_status()
            data = response.json()

            content = data["choices"][0]["message"]["content"]
            return content

        except requests.exceptions.Timeout:
            last_error = "请求超时"
            print(f"AI请求超时，第{attempt}次重试。")
        except requests.exceptions.RequestException as e:
            last_error = str(e)
            print(f"AI请求异常，第{attempt}次重试：{e}")
        except Exception as e:
            last_error = str(e)
            print(f"AI响应解析失败，第{attempt}次重试：{e}")

        if attempt < AI_RETRY_TIMES:
            time.sleep(AI_RETRY_SLEEP)

    print(f"AI分析最终失败：{last_error}")
    return None


def parse_ai_result(content):
    """解析 AI 返回的 JSON。"""
    if not content:
        return None

    text = content.strip()

    # 兼容模型偶尔使用 ```json 包裹的情况
    if text.startswith("```"):
        text = text.replace("```json", "").replace("```", "").strip()

    try:
        import json
        result = json.loads(text)
        relevance = int(result.get("relevance", 0))
        reason = str(result.get("reason", "")).strip()
        summary = str(result.get("summary", "")).strip()

        return {
            "relevance": relevance,
            "reason": reason,
            "summary": summary
        }
    except Exception as e:
        print(f"AI JSON 解析失败：{e}")
        print("原始返回：", text[:500])
        return None


def analyze_items(items):
    """逐条分析资讯，保留达到阈值的内容。"""
    selected = []

    for index, item in enumerate(items, start=1):
        print(f"分析第 {index}/{len(items)} 条：{item['title'][:80]}")

        ai_content = call_novita(item)
        if not ai_content:
            continue

        parsed = parse_ai_result(ai_content)
        if not parsed:
            continue

        relevance = parsed["relevance"]
        print(f"相关性评分：{relevance}")

        if relevance >= RELEVANCE_THRESHOLD:
            selected.append({
                **item,
                "relevance": relevance,
                "reason": parsed["reason"],
                "ai_summary": parsed["summary"]
            })

    selected.sort(key=lambda x: x.get("relevance", 0), reverse=True)
    return selected


def build_email_html(selected):
    """生成邮件 HTML。"""
    if not selected:
        return """
        <html>
        <body>
            <h2>今日未筛选到高相关资讯</h2>
            <p>RSS 抓取和 AI 分析已完成，但没有资讯达到相关性阈值。</p>
        </body>
        </html>
        """

    rows = []
    for i, item in enumerate(selected, start=1):
        rows.append(f"""
        <tr>
            <td style="padding:10px;border-bottom:1px solid #ddd;vertical-align:top;">
                <strong>{i}. {item['title']}</strong><br>
                <span style="color:#666;">来源：{item['source']}｜评分：{item['relevance']}</span><br>
                <span style="color:#333;">{item['ai_summary']}</span><br>
                <span style="color:#888;">相关性理由：{item['reason']}</span><br>
                <a href="{item['link']}">查看原文</a>
            </td>
        </tr>
        """)

    return f"""
    <html>
    <body>
        <h2>股票 RSS 每日精选</h2>
        <p>共筛选出 {len(selected)} 条高相关资讯。</p>
        <table style="width:100%;border-collapse:collapse;">
            {''.join(rows)}
        </table>
    </body>
    </html>
    """


def send_email(selected):
    """通过 Gmail SMTP 发送邮件，带重试和备用端口。"""
    subject = f"股票 RSS 每日精选：{len(selected)} 条高相关资讯"
    html = build_email_html(selected)

    message = MIMEText(html, "html", "utf-8")
    message["From"] = Header(GMAIL_USER, "utf-8")
    message["To"] = Header(TARGET_EMAIL, "utf-8")
    message["Subject"] = Header(subject, "utf-8")

    # Gmail 常用 SMTP 配置：
    # 465: SSL
    # 587: STARTTLS
    smtp_configs = [
        ("smtp.gmail.com", 465, "ssl"),
        ("smtp.gmail.com", 587, "starttls"),
    ]

    last_error = None

    for host, port, mode in smtp_configs:
        for attempt in range(1, 4):
            server = None
            try:
                print(f"尝试连接 Gmail SMTP：{host}:{port}，模式：{mode}，第 {attempt} 次")

                if mode == "ssl":
                    server = smtplib.SMTP_SSL(host, port, timeout=30)
                else:
                    server = smtplib.SMTP(host, port, timeout=30)
                    server.ehlo()
                    server.starttls()
                    server.ehlo()

                server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
                server.sendmail(
                    GMAIL_USER,
                    [TARGET_EMAIL],
                    message.as_string()
                )
                server.quit()

                print("✅ 简报邮件发送完成")
                return

            except Exception as e:
                last_error = e
                print(f"邮件发送失败：{type(e).__name__}: {e}")

                try:
                    if server is not None:
                        server.quit()
                except Exception:
                    pass

                time.sleep(5)

    print(f"邮件发送最终失败：{last_error}")
    sys.exit(1)



def main():
    check_env()

    all_items = []

    for source in RSS_SOURCES:
        items = fetch_rss(source)
        all_items.extend(items)
        time.sleep(1)

    print(f"全部 RSS 共抓取 {len(all_items)} 条资讯")

    selected = analyze_items(all_items)
    print(f"最终入选 {len(selected)} 条资讯")

import json

with open("selected_news.json", "w", encoding="utf-8") as f:
    json.dump(selected, f, ensure_ascii=False, indent=2)

print("已保存 selected_news.json")

    send_email(selected)


if __name__ == "__main__":
    main()

