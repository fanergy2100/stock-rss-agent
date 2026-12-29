import feedparser
import requests
import json
import time
import smtplib
from email.mime.text import MIMEText
from email.utils import formatdate
import os
from urllib.parse import quote
print("NOVITA_API_KEY 是否存在：", bool(NOVITA_API_KEY))
if NOVITA_API_KEY:
    print("密钥前缀：", NOVITA_API_KEY[:6])
    print("密钥长度：", len(NOVITA_API_KEY))
# Cloudflare RSS代理
PROXY_PREFIX = "https://rss-proxy-stock.fanergy.workers.dev/proxy?url="

# ========== 配置区 ==========
# 目标标的列表
TARGET_STOCKS = [
    "中国海洋石油", "腾讯", "心动公司", "PDD",
    "Meta", "宁德时代", "Google", "TSM", "紫金矿业", "Amazon"
]
RELEVANCE_THRESHOLD = 6  # 相关性阈值 >=6才保留
# Novita API
NOVITA_API_KEY = os.getenv("sk_6P943c7in57M8lrkSvo67z84jL8vn2wuyDXflJUyv3E")
MODEL_NAME = "qwen/qwen3.8-max"
API_URL = "https://api.novita.ai/openai/v1/chat/completions"
# Gmail 邮件配置
MAIL_USER = os.getenv("fanergy2100")
MAIL_PASS = os.getenv("ermouxqxinltvmtm")
TARGET_EMAIL = os.getenv("fanergy@qq.com")
# RSS源列表：原有稳定源 + 新增宏观/券商简讯/港股中文源
RSS_FEEDS = [
    # 原有
    {"name":"SCMP","url":"https://www.scmp.com/rss/feed"},
    {"name":"Reuters China","url":"https://www.reutersagency.com/feed/?taxonomy=best-sectors&post_type=best&topic=china"},
    {"name":"TechCrunch","url":"https://techcrunch.com/feed/"},
    {"name":"Bloomberg Economy","url":"https://www.bloomberg.com/politics/feeds/economy.rss"},
    {"name":"FT Companies","url":"https://www.ft.com/rss/companies"},
    {"name":"AAStocks","url":"https://www.aastocks.com/rss/analysis.xml"},
    {"name":"China Daily Business","url":"https://www.chinadaily.com.cn/rss/business.xml"},

    # 新增
    {"name":"CNBC Business","url":"https://www.cnbc.com/id/100003114/device/rss/rss.html"},
    {"name":"MarketWatch MarketPulse","url":"https://feeds.marketwatch.com/marketwatch/marketpulse/"},
    {"name":"Seeking Alpha News","url":"https://seekingalpha.com/feed.xml"}
]
# 本地缓存，用于新闻去重（单次运行内去重）
seen_links = set()
# ============================


def call_llm_analysis(title, summary):
    """调用Novita大模型，返回：匹配标的、相关性分数、情绪、原文摘要"""
    sys_prompt = f"""
你是专业港股/美股投研分析师。
标的列表：{TARGET_STOCKS}
任务：分析这篇新闻/研报简讯标题+摘要。输出严格JSON，不要额外文字。
输出字段：
1. matched_stock：只返回【相关性最高的单个标的名称】，无匹配填null
2. relevance_score：0~10整数，10=极强相关
3. sentiment：positive / neutral / negative
4. brief_summary：中文简短摘要，50字以内
规则：
- 资讯类型包含：公司新闻、券商投行观点、行业数据、进出口、消费PMI、行业协会公告
- 只选一个最相关标的；无关则matched_stock=null，分数0
- 相关性≥6才属于有效资讯
"""
    user_content = f"标题：{title}\n摘要：{summary}"
    payload = {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content}
        ],
        "temperature": 0.2
    }
    headers = {
        "Authorization": f"Bearer {NOVITA_API_KEY}",
        "Content-Type": "application/json"
    }
    try:
        resp = requests.post(API_URL, json=payload, timeout=30, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        raw = data["choices"][0]["message"]["content"].strip()
        # 清洗markdown代码块标记
        if raw.startswith("```json"):
            raw = raw.replace("```json", "").replace("```", "").strip()
        return json.loads(raw)
    except Exception as e:
        print(f"AI分析失败: {str(e)}")
        return None
def fetch_rss(feed_item):
    print(f"\n【源】{feed_item}")
    try:
        feed_url = feed_item["url"]
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
        # RSS抓取走Cloudflare代理
        proxy_url = PROXY_PREFIX + quote(feed_url, safe='')
        res = requests.get(proxy_url, timeout=(8,15), headers=headers)
        res.raise_for_status()
        feed = feedparser.parse(res.text)
        entries = feed.entries
        print(f"共{len(entries)}条资讯")
        return entries
    except Exception as e:
        print(f"⚠️ 该源抓取失败: {str(e)}")
        return []
def send_email(markdown_content):
    msg = MIMEText(markdown_content, "plain", "utf-8")
    msg["Subject"] = "【每日投研RSS简报】"
    msg["From"] = MAIL_USER
    msg["To"] = TARGET_EMAIL
    msg["Date"] = formatdate(localtime=True)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(MAIL_USER, MAIL_PASS)
        smtp.send_message(msg)
    print("✅ 简报邮件发送完成")


def main():
    stock_group = {}
    # 初始化标的分组
    for s in TARGET_STOCKS:
        stock_group[s] = []
    for feed_url in RSS_FEEDS:
        entries = fetch_rss(feed_url)
        for entry in entries:
            link = entry.get("link", "")
            if not link or link in seen_links:
                continue
            seen_links.add(link)
            title = entry.get("title", "")
            summary = entry.get("summary", "")
            ai_result = call_llm_analysis(title, summary)
            time.sleep(0.3)
            if not ai_result:
                continue
            match_stock = ai_result.get("matched_stock")
            score = ai_result.get("relevance_score", 0)
            if match_stock is None or score < RELEVANCE_THRESHOLD:
                continue
            # 存入对应标的分组
            stock_group[match_stock].append({
                "title": title,
                "link": link,
                "score": score,
                "sentiment": ai_result["sentiment"],
                "summary": ai_result["brief_summary"]
            })
    # 生成Markdown简报
    md_lines = []
    md_lines.append("# 每日股票RSS资讯简报")
    md_lines.append(f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    has_news = False
    for stock_name, news_list in stock_group.items():
        if len(news_list) == 0:
            continue
        has_news = True
        md_lines.append(f"\n## {stock_name}")
        # 按相关性分数降序排序
        news_list.sort(key=lambda x: x["score"], reverse=True)
        for news in news_list:
            md_lines.append(f"- 【相关性:{news['score']} | {news['sentiment']}】[{news['title']}]({news['link']})")
            md_lines.append(f"  > {news['summary']}")
    if not has_news:
        md_lines.append(f"\n> 今日没有相关性≥{RELEVANCE_THRESHOLD}的资讯")
    final_md = "\n".join(md_lines)
    send_email(final_md)


if __name__ == "__main__":
    main()
